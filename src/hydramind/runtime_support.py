"""Support loaders and factories for runtime assembly."""

from __future__ import annotations

import importlib.util
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from hydramind.control import (
    GatePolicyMode,
    InMemorySessionStore,
    NodeGatePolicy,
    SessionStore,
    SqliteSessionStore,
    TaskContract,
)
from hydramind.control.models import WorkflowBlueprint, WorkflowNodeSpec
from hydramind.control.verifier_contracts import gate_policy_for_task_contract
from hydramind.gating import GateRegistry
from hydramind.harness import (
    ModelProvider,
    ToolSpec,
    create_model_provider_from_env,
)
from hydramind.memory import (
    InMemoryMemoryStore,
    MemoryStore,
    SqliteMemoryStore,
)
from hydramind.orchestration import ToolProvider
from hydramind.queue import (
    InMemoryQueueAdapter,
    QueueAdapter,
    RedisStreamQueueAdapter,
)

MemoryStoreBuilder = Callable[[str | Path | None], MemoryStore]

DEFAULT_MAX_DELIVERY_ATTEMPTS = 3

_MEMORY_STORE_BUILDERS: dict[str, MemoryStoreBuilder] = {}


def create_session_store(kind: str, path: str | Path | None = None) -> SessionStore:
    normalized = kind.lower().replace("-", "_")
    if normalized in {"memory", "in_memory"}:
        return InMemorySessionStore()
    if normalized == "sqlite":
        if path is None:
            raise ValueError("sqlite session store requires --store-path")
        return SqliteSessionStore(path)
    raise ValueError(f"unknown session store kind {kind!r}")


def create_memory_store(kind: str, path: str | Path | None = None) -> MemoryStore:
    normalized = _normalize_memory_store_kind(kind)
    builder = _MEMORY_STORE_BUILDERS.get(normalized)
    if builder is not None:
        return builder(path)
    raise ValueError(f"unknown memory store kind {kind!r}")


def register_memory_store(
    kind: str,
    builder: MemoryStoreBuilder,
    *,
    replace: bool = False,
) -> None:
    """Register a process-local memory-store builder for runtime assembly."""

    normalized = _normalize_memory_store_kind(kind)
    if normalized in _MEMORY_STORE_BUILDERS and not replace:
        raise ValueError(f"memory store kind {kind!r} is already registered")
    _MEMORY_STORE_BUILDERS[normalized] = builder


def registered_memory_store_kinds() -> tuple[str, ...]:
    """Return registered memory-store kinds in deterministic order."""

    return tuple(sorted(_MEMORY_STORE_BUILDERS))


def reset_memory_store_registry() -> None:
    """Restore the built-in process-local memory-store registry."""

    _MEMORY_STORE_BUILDERS.clear()
    register_memory_store("memory", _build_in_memory_memory_store)
    register_memory_store("in_memory", _build_in_memory_memory_store)
    register_memory_store("sqlite", _build_sqlite_memory_store)


def _normalize_memory_store_kind(kind: str) -> str:
    return kind.lower().replace("-", "_")


def _build_in_memory_memory_store(path: str | Path | None = None) -> MemoryStore:
    if path is not None:
        raise ValueError("in-memory memory store does not accept a path")
    return InMemoryMemoryStore()


def _build_sqlite_memory_store(path: str | Path | None = None) -> MemoryStore:
    if path is None:
        raise ValueError("sqlite memory store requires --memory-store-path")
    return SqliteMemoryStore(path)


def create_queue_adapter(
    kind: str,
    *,
    redis_url: str | None = None,
    stream_key: str = "hydramind:sessions",
    group_name: str = "hydramind-workers",
    consumer_name: str = "hydramind-worker",
    visibility_timeout_seconds: float | None = 60.0,
    max_delivery_attempts: int | None = DEFAULT_MAX_DELIVERY_ATTEMPTS,
) -> QueueAdapter:
    normalized = kind.lower().replace("-", "_")
    if normalized in {"memory", "in_memory"}:
        return InMemoryQueueAdapter(max_delivery_attempts=max_delivery_attempts)
    if normalized in {"redis", "redis_stream"}:
        if redis_url is None:
            raise ValueError("redis queue adapter requires --queue-redis-url")
        return RedisStreamQueueAdapter(
            url=redis_url,
            stream_key=stream_key,
            group_name=group_name,
            consumer_name=consumer_name,
            visibility_timeout_seconds=visibility_timeout_seconds,
            max_delivery_attempts=max_delivery_attempts,
        )
    raise ValueError(f"unknown queue adapter kind {kind!r}")


def create_provider(provider_name: str | None) -> ModelProvider:
    return _create_provider(provider_name)


def _create_provider(provider_name: str | None) -> ModelProvider:
    if provider_name is None or provider_name == "env":
        return create_model_provider_from_env()
    if provider_name == "mock":
        # Explicitly offline replay/testing affordance (NOT production model access).
        # Deterministic replay/test support lives in hydramind.testing with
        # non-agent semantics; the offline examples (S0 replay regressions) use
        # this `--provider mock` path. Imported lazily so the production provider
        # path never pulls in the testing namespace.
        from hydramind.testing import MockProvider

        return MockProvider()
    env = dict(os.environ)
    env["HYDRAMIND_PROVIDER"] = provider_name
    return create_model_provider_from_env(env)


def load_workflow_blueprint(path: str | Path) -> WorkflowBlueprint:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise TypeError(f"workflow YAML at {path} must be a mapping")
    nodes = raw.get("nodes")
    if not isinstance(nodes, list):
        raise TypeError(f"workflow YAML at {path} must contain nodes: []")
    name = raw.get("name", Path(path).stem)
    version = raw.get("version", "1")
    if not isinstance(name, str):
        raise TypeError(f"workflow YAML at {path} name must be a string")
    if not isinstance(version, str):
        raise TypeError(f"workflow YAML at {path} version must be a string")
    raw_result_nodes = raw.get("result_nodes")
    result_nodes: tuple[str, ...] | None = None
    if raw_result_nodes is not None:
        if isinstance(raw_result_nodes, str) or not isinstance(raw_result_nodes, (list, tuple)):
            raise TypeError(f"workflow YAML at {path} result_nodes must be a list of node keys")
        parsed_results: list[str] = []
        for index, item in enumerate(raw_result_nodes):
            if not isinstance(item, str):
                raise TypeError(
                    f"workflow YAML at {path} result_nodes[{index}] must be a string"
                )
            parsed_results.append(item)
        result_nodes = tuple(parsed_results)
    return WorkflowBlueprint(
        name=name,
        version=version,
        nodes=tuple(_node_from_dict(item) for item in nodes),
        result_nodes=result_nodes,
        max_steps=_optional_positive_int(
            raw.get("max_steps"), owner=f"workflow YAML at {path} max_steps"
        ),
        max_tool_rounds=_optional_positive_int(
            raw.get("max_tool_rounds"), owner=f"workflow YAML at {path} max_tool_rounds"
        ),
        max_concurrency=_optional_positive_int(
            raw.get("max_concurrency"), owner=f"workflow YAML at {path} max_concurrency"
        ),
    )


def _optional_positive_int(raw: Any, *, owner: str) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise TypeError(f"{owner} must be an integer")
    if raw < 1:
        raise ValueError(f"{owner} must be >= 1")
    return raw


def load_gate_registry(path: str | Path) -> GateRegistry | None:
    gate_path = Path(path)
    if not gate_path.exists():
        return None
    spec = importlib.util.spec_from_file_location("_hydramind_example_gates", gate_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"could not load gate module {gate_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    factory = getattr(module, "build_gate_registry", None)
    if factory is None:
        return None
    registry = factory()
    if not isinstance(registry, GateRegistry):
        raise TypeError(f"{gate_path} build_gate_registry() must return GateRegistry")
    return registry


def load_env_file(path: str | Path) -> None:
    env_path = Path(path)
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _node_from_dict(raw: Any) -> WorkflowNodeSpec:
    if not isinstance(raw, dict):
        raise TypeError("workflow node must be a mapping")
    node_key = raw.get("key")
    role = raw.get("role")
    if not isinstance(node_key, str):
        raise TypeError("workflow node key must be a string")
    if not isinstance(role, str):
        raise TypeError(f"node {node_key!r} role must be a string")
    requires = raw.get("requires", ())
    if not isinstance(requires, (list, tuple)):
        raise TypeError(f"node {raw.get('key')!r} requires must be a list")
    config = raw.get("config", {})
    if not isinstance(config, dict):
        raise TypeError(f"node {raw.get('key')!r} config must be a mapping")
    normalized_config = dict(config)
    if "gate_policy" in normalized_config:
        raise ValueError(
            f"node {node_key!r} gate_policy must be a top-level typed field"
        )
    gate_policy = _node_gate_policy(raw.get("gate_policy"), node_key=node_key)
    if gate_policy is None:
        gate_policy = _derived_gate_policy(normalized_config, node_key=node_key)
    tools_declared = (
        ("tools" in raw and raw.get("tools") is not None)
        or ("tools" in config and config.get("tools") is not None)
    )
    declared_tools = _workflow_node_declared_tools(
        raw=raw,
        config=normalized_config,
        node_key=node_key,
    )
    if tools_declared:
        normalized_config["tools"] = list(declared_tools)
    else:
        normalized_config.pop("tools", None)
    description = raw.get("description", "")
    if not isinstance(description, str):
        raise TypeError(f"node {node_key!r} description must be a string")
    required_keys = _normalize_tool_names(
        requires,
        owner=f"workflow node {node_key!r} requires",
    )
    return WorkflowNodeSpec(
        key=node_key,
        role=role,
        description=description,
        requires=required_keys,
        gate_policy=gate_policy,
        config=normalized_config,
    )


def _derived_gate_policy(config: dict[str, Any], *, node_key: str) -> NodeGatePolicy:
    """Derive an omitted policy from the node's task contract, as goal nodes do."""

    raw_contract = config.get("task_contract")
    if raw_contract is None:
        return gate_policy_for_task_contract(TaskContract())
    if not isinstance(raw_contract, dict):
        raise TypeError(f"node {node_key!r} task_contract must be a mapping")
    contract = TaskContract.model_validate_json(
        json.dumps(raw_contract, ensure_ascii=False), strict=True
    )
    return gate_policy_for_task_contract(contract)


def _node_gate_policy(raw: Any, *, node_key: str) -> NodeGatePolicy | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise TypeError(f"node {node_key!r} gate_policy must be a mapping")
    expected = {"mode", "profile_ref", "profile_version", "profile_digest"}
    unknown = set(raw).difference(expected)
    missing = expected.difference(raw)
    if unknown or missing:
        raise ValueError(
            f"node {node_key!r} gate_policy fields invalid; "
            f"missing={sorted(missing)}, unknown={sorted(unknown)}"
        )
    values = {name: raw[name] for name in expected}
    if not all(isinstance(values[name], str) for name in expected):
        raise TypeError(f"node {node_key!r} gate_policy fields must be strings")
    try:
        mode = GatePolicyMode(values["mode"])
    except ValueError as exc:
        raise ValueError(
            f"node {node_key!r} gate_policy mode must be required|no_gate_required"
        ) from exc
    return NodeGatePolicy(
        mode=mode,
        profile_ref=values["profile_ref"],
        profile_version=values["profile_version"],
        profile_digest=values["profile_digest"],
    )


def _workflow_node_declared_tools(
    *,
    raw: dict[str, Any],
    config: dict[str, Any],
    node_key: str,
) -> tuple[str, ...]:
    if "tools" in raw and "tools" in config:
        raise ValueError(
            f"workflow node {node_key!r} declares tools in both typed and config fields"
        )
    names: list[str] = []
    for owner, raw_names in (
        (f"workflow node {node_key!r} tools", raw.get("tools")),
        (f"workflow node {node_key!r} config.tools", config.get("tools")),
    ):
        for name in _normalize_tool_names(raw_names, owner=owner):
            if name not in names:
                names.append(name)
    return tuple(names)

def _normalize_tool_names(raw: Any, *, owner: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    if isinstance(raw, str) or not isinstance(raw, (list, tuple)):
        raise TypeError(f"{owner} must be a list of tool names")
    names: list[str] = []
    for index, item in enumerate(raw):
        if not isinstance(item, str):
            raise TypeError(f"{owner}[{index}] must be a tool name string")
        name = item.strip()
        if not name:
            raise ValueError(f"{owner}[{index}] must not be empty")
        if name not in names:
            names.append(name)
    return tuple(names)


def _tools_from_node_config(config: dict[str, Any], node_key: str) -> tuple[str, ...]:
    return _normalize_tool_names(
        config.get("tools"),
        owner=f"workflow node {node_key!r} config.tools",
    )


class WorkflowToolProvider:
    """Expose only the tool names declared by each workflow YAML node."""

    def __init__(self, blueprint: WorkflowBlueprint, base: ToolProvider) -> None:
        self._base = base
        self._tools_by_node = {
            node.key: _tools_from_node_config(node.config, node.key)
            for node in blueprint.nodes
        }
        self._validate_declared_tools()

    def tools_for(self, node_key: str) -> list[ToolSpec]:
        allowed = self._tools_by_node.get(node_key, ())
        if not allowed:
            return []
        specs_for = getattr(self._base, "specs_for", None)
        if callable(specs_for):
            specs = list(specs_for(allowed))
        else:
            allowed_names = set(allowed)
            specs = [
                spec
                for spec in self._base.tools_for(node_key)
                if spec.name in allowed_names
            ]
        returned_names = {spec.name for spec in specs}
        missing = [name for name in allowed if name not in returned_names]
        if missing:
            raise ValueError(
                f"workflow node {node_key!r} declares unavailable tool(s): "
                f"{', '.join(missing)}"
            )
        return specs

    def _validate_declared_tools(self) -> None:
        for node_key, names in self._tools_by_node.items():
            if names:
                self.tools_for(node_key)


reset_memory_store_registry()
