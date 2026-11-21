"""Goal planning contracts and contract-level projection helpers."""

from __future__ import annotations

import json
from typing import Any, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from hydramind.control import (
    GoalArtifactQualityContract,
    GoalWorkflowProposal,
    NodeResolution,
    RecipeInstanceBinding,
    RuntimeSession,
    TaskContract,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.execution_authority import validate_workflow_execution_authority
from hydramind.control.states import SessionOrchestration
from hydramind.control.verifier_contracts import gate_policy_for_task_contract
from hydramind.control.workflow_contract import (
    RESERVED_NODE_CONFIG_FIELDS,
    WorkflowAdmissionError,
    validate_workflow_blueprint,
    workflow_blueprint_digest,
)
from hydramind.control.workflow_contract import (
    NodeExecutionMode as NodeExecutionMode,
)
from hydramind.mas import AgentSpec, TeamSpec, require_executed_team
from hydramind.orchestration.goal_repair import DecisionRequest, ReplanNodeFacts
from hydramind.orchestration.memory_context import MemoryContextPolicy


class PlannerOutputError(Exception):
    """The orchestrator's output could not be parsed into a plan or delta.

    Raised only for malformed model output; deliberately not a ``ValueError``
    so a broad ``except ValueError`` never mistakes a code defect for it.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.invocation: dict[str, Any] | None = None


def resolve_node_execution_mode(node_config: dict[str, Any]) -> NodeExecutionMode:
    """Parse a node config into its typed execution mode (fail-closed).

    The explicit ``execution_mode`` string (default ``"direct"``) maps to a
    :class:`NodeExecutionMode` member. Workflow admission separately requires a
    ``mas_team`` payload and ``execution_mode="team"`` to agree; an unknown or
    removed value raises ``ValueError`` instead of selecting a path implicitly.
    """

    raw = node_config.get("execution_mode", NodeExecutionMode.DIRECT.value)
    if not isinstance(raw, str):
        raise ValueError("node execution_mode must be a string")
    try:
        return NodeExecutionMode(raw)
    except ValueError as exc:
        valid = "|".join(mode.value for mode in NodeExecutionMode)
        raise ValueError(
            f"unknown node execution_mode {raw!r}; expected one of {valid}"
        ) from exc


class PlanTaskSpec(BaseModel):
    """One executable task in a goal-derived plan."""

    model_config = ConfigDict(frozen=True)

    key: str
    role: str = "executor"
    description: str = ""
    agent: AgentSpec | None = None
    team: TeamSpec | None = None
    requires: tuple[str, ...] = ()
    contract: TaskContract = Field(default_factory=TaskContract)
    tools: tuple[str, ...] = ()
    execution_mode: NodeExecutionMode = NodeExecutionMode.DIRECT
    goal_quality_target: bool = False
    config: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_native_mas_contracts(self) -> Self:
        if self.agent is not None and self.team is not None:
            raise ValueError("PlanTaskSpec cannot declare both agent and team")
        if self.agent is not None:
            require_declared_tools_allowed(
                declared=self.agent.tools,
                allowed=self.tools,
                owner=f"agent {self.agent.id!r}",
            )
        if self.team is not None:
            require_declared_tools_allowed(
                declared=self.team.declared_tools(),
                allowed=self.tools,
                owner=f"team {self.team.id!r}",
            )
            require_executed_team(self.team)
        return self

    def to_workflow_node(self) -> WorkflowNodeSpec:
        if self.team is not None and self.execution_mode is not NodeExecutionMode.TEAM:
            raise WorkflowAdmissionError(
                f"task {self.key!r} team requires execution_mode='team'"
            )
        if self.team is None and self.execution_mode is NodeExecutionMode.TEAM:
            raise WorkflowAdmissionError(
                f"task {self.key!r} execution_mode='team' requires a team"
            )
        shadowed = sorted(RESERVED_NODE_CONFIG_FIELDS.intersection(self.config))
        if shadowed:
            raise WorkflowAdmissionError(
                f"task {self.key!r} config shadows reserved typed field(s): {shadowed}"
            )
        config = dict(self.config)
        if self.agent is not None:
            config["mas_agent"] = self.agent.model_dump(mode="json")
        if self.team is not None:
            config["mas_team"] = self.team.model_dump(mode="json")
        config["tools"] = list(self.tools)
        config["execution_mode"] = self.execution_mode.value
        if self.contract != TaskContract():
            config["task_contract"] = self.contract.model_dump(mode="json")
        return WorkflowNodeSpec(
            key=self.key,
            role=self.role,
            description=self.description,
            requires=self.requires,
            goal_quality_target=self.goal_quality_target,
            gate_policy=gate_policy_for_task_contract(self.contract),
            config=config,
        )

    @classmethod
    def from_workflow_node(cls, node: WorkflowNodeSpec) -> PlanTaskSpec:
        """Recover the full task contract from its authoritative node encoding."""

        config = dict(node.config)
        if "tools" not in config:
            raise WorkflowAdmissionError(f"goal workflow node {node.key!r} is missing tools")
        raw_tools = config.pop("tools")
        if not isinstance(raw_tools, list) or not all(
            isinstance(tool, str) for tool in raw_tools
        ):
            raise WorkflowAdmissionError(f"goal workflow node {node.key!r} tools must be a list")
        if "execution_mode" not in config:
            raise WorkflowAdmissionError(
                f"goal workflow node {node.key!r} is missing execution_mode"
            )
        raw_mode = config.pop("execution_mode")
        if not isinstance(raw_mode, str):
            raise WorkflowAdmissionError(
                f"goal workflow node {node.key!r} execution_mode must be a string"
            )
        try:
            execution_mode = NodeExecutionMode(raw_mode)
        except ValueError as exc:
            raise WorkflowAdmissionError(
                f"goal workflow node {node.key!r} has invalid execution_mode"
            ) from exc

        raw_agent = config.pop("mas_agent", None)
        raw_team = config.pop("mas_team", None)
        raw_contract = config.pop("task_contract", None)
        if raw_agent is not None and not isinstance(raw_agent, dict):
            raise WorkflowAdmissionError(f"goal workflow node {node.key!r} mas_agent is invalid")
        if raw_team is not None and not isinstance(raw_team, dict):
            raise WorkflowAdmissionError(f"goal workflow node {node.key!r} mas_team is invalid")
        if raw_contract is not None and not isinstance(raw_contract, dict):
            raise WorkflowAdmissionError(
                f"goal workflow node {node.key!r} task_contract is invalid"
            )
        contract = (
            TaskContract.model_validate(raw_contract)
            if raw_contract is not None
            else TaskContract()
        )
        expected_gate_policy = gate_policy_for_task_contract(contract)
        if node.gate_policy != expected_gate_policy:
            raise WorkflowAdmissionError(
                f"goal workflow node {node.key!r} gate_policy does not match "
                "its persisted TaskContract"
            )
        return cls(
            key=node.key,
            role=node.role,
            description=node.description,
            agent=(AgentSpec.model_validate(raw_agent) if raw_agent is not None else None),
            team=(TeamSpec.model_validate(raw_team) if raw_team is not None else None),
            requires=node.requires,
            contract=contract,
            tools=tuple(raw_tools),
            execution_mode=execution_mode,
            goal_quality_target=node.goal_quality_target,
            config=config,
        )


class PlanRecipeInstance(BaseModel):
    """An explicit main choice to instantiate one user recipe."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    recipe_name: str = Field(min_length=1)
    instance_id: str = Field(min_length=1, pattern=r"^[^/]+$")
    entry_requires: dict[str, tuple[str, ...]] = Field(default_factory=dict)


class GoalSpec(BaseModel):
    """User-facing goal input for dynamic MAS execution."""

    model_config = ConfigDict(frozen=True)

    objective: str
    constraints: tuple[str, ...] = ()
    success_criteria: tuple[str, ...] = ()
    available_tools: tuple[str, ...] = ()
    required_tools: tuple[str, ...] = ()
    expected_artifacts: tuple[str, ...] = ()
    agents: tuple[AgentSpec, ...] = ()
    teams: tuple[TeamSpec, ...] = ()
    suggested_tasks: tuple[PlanTaskSpec, ...] = ()
    recipes: tuple[WorkflowBlueprint, ...] = ()
    memory_context: MemoryContextPolicy | None = None
    quality_contract: GoalArtifactQualityContract | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_native_mas_inventory(self) -> Self:
        validate_unique_ids(
            (agent.id for agent in self.agents),
            label="goal agents",
        )
        validate_unique_ids(
            (team.id for team in self.teams),
            label="goal teams",
        )
        return self


class ExecutionPlan(BaseModel):
    """Runtime plan produced from a goal."""

    model_config = ConfigDict(frozen=True)

    name: str
    goal: GoalSpec
    tasks: tuple[PlanTaskSpec, ...]
    recipe_instances: tuple[RecipeInstanceBinding, ...] = ()
    version: str = "1"
    rationale: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)

    def to_blueprint(self) -> WorkflowBlueprint:
        return WorkflowBlueprint(
            name=self.name,
            version=self.version,
            nodes=tuple(task.to_workflow_node() for task in self.tasks),
        )

    def to_goal_workflow_proposal(self) -> GoalWorkflowProposal:
        admitted = admit_goal_plan(self)
        return GoalWorkflowProposal(
            goal=admitted.goal.model_dump(mode="json"),
            blueprint=admitted.to_blueprint(),
            recipe_instances=admitted.recipe_instances,
            plan_annotations={
                "rationale": admitted.rationale,
                "metadata": admitted.metadata,
            },
        )

    @classmethod
    def from_goal_workflow(
        cls,
        *,
        goal: GoalSpec,
        blueprint: WorkflowBlueprint,
        plan_annotations: dict[str, Any],
        recipe_instances: tuple[RecipeInstanceBinding, ...] = (),
    ) -> ExecutionPlan:
        if blueprint.result_nodes is not None:
            raise WorkflowAdmissionError(
                "autonomous workflow blueprints must not declare result_nodes"
            )
        unknown = sorted(set(plan_annotations).difference({"rationale", "metadata"}))
        if unknown:
            raise WorkflowAdmissionError(f"goal plan annotations contain unknown field(s): {unknown}")
        rationale = plan_annotations.get("rationale", "")
        metadata = plan_annotations.get("metadata", {})
        if not isinstance(rationale, str):
            raise WorkflowAdmissionError("goal plan rationale annotation must be a string")
        if not isinstance(metadata, dict):
            raise WorkflowAdmissionError("goal plan metadata annotation must be an object")
        return admit_goal_plan(
            cls(
                name=blueprint.name,
                goal=goal,
                tasks=tuple(
                    PlanTaskSpec.from_workflow_node(node)
                    for node in blueprint.nodes
                ),
                recipe_instances=recipe_instances,
                version=blueprint.version,
                rationale=rationale,
                metadata=metadata,
            )
        )

    def apply_delta(self, delta: PlanDelta) -> ExecutionPlan:
        from hydramind.orchestration.recipe_planning import expand_recipe_instances

        cancelled = set(delta.cancel_recipe_instances)
        known = {binding.instance_id for binding in self.recipe_instances}
        if len(cancelled) != len(delta.cancel_recipe_instances) or cancelled - known:
            raise PlannerOutputError("cancel_recipe_instances must name distinct existing instances")
        removed_members = {key for binding in self.recipe_instances
                           if binding.instance_id in cancelled for key in binding.node_keys}
        tasks_by_key = {task.key: task for task in self.tasks if task.key not in removed_members}
        for key in delta.remove_task_keys:
            if key not in tasks_by_key:
                raise PlannerOutputError(f"cannot remove unknown task {key!r}")
            del tasks_by_key[key]
        for task in delta.update_tasks:
            if task.key not in tasks_by_key:
                raise PlannerOutputError(f"cannot update unknown task {task.key!r}")
            tasks_by_key[task.key] = task
        for task in delta.add_tasks:
            if task.key in tasks_by_key:
                raise PlannerOutputError(f"cannot add duplicate task {task.key!r}")
            tasks_by_key[task.key] = task
        try:
            recipe_tasks, new_bindings = expand_recipe_instances(self.goal, delta.add_recipe_instances)
        except WorkflowAdmissionError as exc:
            raise PlannerOutputError(str(exc)) from exc
        for task in recipe_tasks:
            if task.key in tasks_by_key:
                raise PlannerOutputError(f"cannot add duplicate task {task.key!r}")
            tasks_by_key[task.key] = task
        bindings = tuple(binding for binding in self.recipe_instances
                         if binding.instance_id not in cancelled) + new_bindings
        ordered_keys = [task.key for task in self.tasks if task.key in tasks_by_key]
        ordered_keys.extend(task.key for task in delta.add_tasks)
        ordered_keys.extend(task.key for task in recipe_tasks)
        updated_tasks = tuple(tasks_by_key[key] for key in ordered_keys)
        metadata = dict(self.metadata)
        if delta.rationale:
            metadata["last_plan_delta_rationale"] = delta.rationale
        diagnostics = delta.metadata.get("planner_diagnostics")
        if isinstance(diagnostics, dict):
            metadata["last_plan_delta_diagnostics"] = dict(diagnostics)
        try:
            # The delta content is model output: an inadmissible result plan
            # is malformed output, not a defect.
            validate_requires(updated_tasks)
            return admit_goal_plan(
                self.model_copy(update={"tasks": updated_tasks, "metadata": metadata, "recipe_instances": bindings})
            )
        except WorkflowAdmissionError as exc:
            raise PlannerOutputError(str(exc)) from exc


def recover_goal_execution_plan(session: RuntimeSession) -> ExecutionPlan:
    """Recover one admitted plan from the session's authoritative goal workflow."""

    if session.goal is None:
        raise ValueError(f"session {session.id} is not a goal-backed session")
    if workflow_blueprint_digest(session.workflow_blueprint) != session.workflow_digest:
        raise ValueError(
            f"session {session.id} authoritative workflow digest is invalid"
        )
    return ExecutionPlan.from_goal_workflow(
        goal=GoalSpec.model_validate_json(json.dumps(session.goal)),
        blueprint=session.workflow_blueprint,
        plan_annotations=session.goal_plan_annotations,
        recipe_instances=session.recipe_instances,
    )


def validate_goal_workflow_proposal(proposal: GoalWorkflowProposal) -> None:
    """Canonically admit the opaque goal/workflow unit received by Control."""

    try:
        goal = GoalSpec.model_validate_json(json.dumps(proposal.goal))
    except ValidationError as exc:
        raise WorkflowAdmissionError(f"goal is invalid: {exc}") from exc
    if goal.required_tools:
        raise WorkflowAdmissionError(
            "goal required_tools is unsupported until a typed required-effect "
            "verification contract is available"
        )
    try:
        ExecutionPlan.from_goal_workflow(
            goal=goal,
            blueprint=proposal.blueprint,
            plan_annotations=proposal.plan_annotations,
            recipe_instances=proposal.recipe_instances,
        )
    except ValidationError as exc:
        raise WorkflowAdmissionError(f"goal workflow is invalid: {exc}") from exc


class PlanDelta(BaseModel):
    """One orchestrator revise decision: a plan change, ``complete``, or neither.

    ``resolution`` answers an acceptance failure; Control applies it as given.
    An ``accept`` names the failed delivery checks it accepts in ``accepted_checks``.
    An empty delta is a no-change decision, never completion (ADR-0014 D1);
    ``complete`` names in ``result_nodes`` the tasks whose output is the result.
    """

    model_config = ConfigDict(frozen=True)

    add_tasks: tuple[PlanTaskSpec, ...] = ()
    add_recipe_instances: tuple[PlanRecipeInstance, ...] = ()
    cancel_recipe_instances: tuple[str, ...] = ()
    remove_task_keys: tuple[str, ...] = ()
    update_tasks: tuple[PlanTaskSpec, ...] = ()
    rationale: str = ""
    feedback_refs: tuple[str, ...] = ()
    complete: bool = False
    result_nodes: tuple[str, ...] = ()
    resolution: NodeResolution | None = None
    accepted_checks: tuple[str, ...] = ()
    metadata: dict[str, Any] = Field(default_factory=dict)

    @property
    def has_changes(self) -> bool:
        return bool(self.add_tasks or self.update_tasks or self.remove_task_keys
                    or self.add_recipe_instances or self.cancel_recipe_instances)


class PlannerProvider(Protocol):
    """Produces or revises executable plans from goals and feedback."""

    async def initial_plan(self, goal: GoalSpec) -> ExecutionPlan: ...

    async def revise_plan(
        self,
        goal: GoalSpec,
        current_plan: ExecutionPlan,
        feedback: tuple[str, ...] = (),
        *,
        node_facts: tuple[ReplanNodeFacts, ...] = (),
        decision: DecisionRequest | None = None,
    ) -> PlanDelta: ...


def admit_goal_plan(
    plan: ExecutionPlan,
    *,
    expected_goal: GoalSpec | None = None,
) -> ExecutionPlan:
    """Canonically admit one untrusted goal plan before factory or Control use."""

    from hydramind.orchestration.recipe_planning import (
        validate_recipe_expansion,
        validate_recipe_sources,
    )

    validate_recipe_sources(plan.goal)
    validate_recipe_expansion(plan.goal, plan.to_blueprint(), plan.recipe_instances)
    if expected_goal is not None and plan.goal != expected_goal:
        raise WorkflowAdmissionError("planner plan goal does not match the submitted goal")
    keys = [task.key for task in plan.tasks]
    duplicates = sorted({key for key in keys if keys.count(key) > 1})
    if duplicates:
        raise WorkflowAdmissionError(f"goal plan contains duplicate task key(s): {duplicates}")
    validate_requires(plan.tasks)
    for task in plan.tasks:
        unknown = sorted(set(task.tools).difference(plan.goal.available_tools))
        if unknown:
            raise WorkflowAdmissionError(
                f"task {task.key!r} uses undeclared tool(s): {unknown}"
            )
    admitted = with_goal_quality_contract(with_goal_expected_artifacts(plan))
    validate_recipe_expansion(admitted.goal, admitted.to_blueprint(), admitted.recipe_instances)
    validate_workflow_blueprint(admitted.to_blueprint())
    validate_workflow_execution_authority(admitted.to_blueprint(), SessionOrchestration.AUTONOMOUS)
    return admitted


def with_goal_expected_artifacts(plan: ExecutionPlan) -> ExecutionPlan:
    tasks_with_goal_expected_artifacts(plan.tasks, plan.goal)
    return plan


def with_goal_quality_contract(plan: ExecutionPlan) -> ExecutionPlan:
    if plan.goal.quality_contract is None:
        if any(task.goal_quality_target for task in plan.tasks):
            raise WorkflowAdmissionError("goal quality target requires a goal quality_contract")
        return plan
    targets = [task for task in plan.tasks if task.goal_quality_target]
    if len(targets) != 1:
        raise WorkflowAdmissionError(
            "goal quality_contract requires exactly one explicit goal_quality_target task"
        )
    target = targets[0]
    if plan.goal.expected_artifacts:
        missing = sorted(
            set(plan.goal.expected_artifacts).difference(
                target.contract.expected_artifacts
            )
        )
        if missing:
            raise WorkflowAdmissionError(
                "goal quality target must explicitly own all goal "
                f"expected_artifacts; task {target.key!r} is missing {missing}"
            )
    if target.contract.quality_contract is not None:
        if target.contract.quality_contract != plan.goal.quality_contract:
            raise WorkflowAdmissionError("explicit goal quality target conflicts with goal contract")
        return plan
    contract = target.contract.model_copy(
        update={"quality_contract": plan.goal.quality_contract}
    )
    return plan.model_copy(
        update={
            "tasks": tuple(
                task.model_copy(update={"contract": contract})
                if task.key == target.key
                else task
                for task in plan.tasks
            )
        }
    )


def tasks_with_goal_expected_artifacts(
    tasks: tuple[PlanTaskSpec, ...],
    goal: GoalSpec,
) -> tuple[PlanTaskSpec, ...]:
    if not goal.expected_artifacts:
        return tasks
    declared = {
        artifact
        for task in tasks
        for artifact in task.contract.expected_artifacts
    }
    missing = tuple(
        artifact
        for artifact in goal.expected_artifacts
        if artifact not in declared
    )
    if missing:
        raise WorkflowAdmissionError(
            "goal expected_artifacts require explicit task contract binding for: "
            f"{list(missing)}"
        )
    return tasks


def validate_requires(tasks: tuple[PlanTaskSpec, ...]) -> None:
    known = {task.key for task in tasks}
    for task in tasks:
        missing = [key for key in task.requires if key not in known]
        if missing:
            raise WorkflowAdmissionError(
                f"task {task.key!r} requires unknown task(s): {missing}"
            )


def require_declared_tools_allowed(
    *,
    declared: tuple[str, ...],
    allowed: tuple[str, ...],
    owner: str,
) -> None:
    if not declared:
        return
    if not allowed:
        raise ValueError(f"{owner} declares tools but task allows no tools")
    unknown = sorted(set(declared).difference(allowed))
    if unknown:
        raise ValueError(
            f"{owner} declares tool(s) outside task tools: {unknown}"
        )


def validate_unique_ids(values: Any, *, label: str) -> None:
    ids = list(values)
    duplicates = sorted({item for item in ids if ids.count(item) > 1})
    if duplicates:
        raise ValueError(f"{label} must not contain duplicate id(s): {duplicates}")
