"""Control admission of recipe membership, external edges and business revisions."""

from __future__ import annotations

from dataclasses import replace

from hydramind.control.gate_routes import DecisionRefusedError
from hydramind.control.models import (
    OrchestratorDecision,
    RecipeInstanceBinding,
    RuntimeSession,
    WorkflowBlueprint,
)
from hydramind.control.session_workflow import WorkflowRevisionSummary, analyze_workflow_revision
from hydramind.control.states import NodeResolution, NodeStatus
from hydramind.control.workflow_contract import WorkflowAdmissionError


def validate_recipe_bindings(
    blueprint: WorkflowBlueprint, bindings: tuple[RecipeInstanceBinding, ...],
) -> None:
    """Validate membership and cross-boundary edges independently of model parsing."""

    nodes = {node.key: node for node in blueprint.nodes}
    owners: dict[str, RecipeInstanceBinding] = {}
    ids: set[str] = set()
    for binding in bindings:
        if (not binding.instance_id.strip() or "/" in binding.instance_id
                or binding.instance_id in ids or not binding.recipe_name.strip()):
            raise WorkflowAdmissionError("invalid or duplicate recipe instance identity")
        ids.add(binding.instance_id)
        members = set(binding.node_keys)
        if not members or len(members) != len(binding.node_keys) or not members <= nodes.keys():
            raise WorkflowAdmissionError("recipe members must be distinct blueprint nodes")
        if any(key in owners for key in members):
            raise WorkflowAdmissionError("recipe instances overlap")
        namespace = f"{binding.instance_id}/"
        if {key for key in nodes if key.startswith(namespace)} != members:
            raise WorkflowAdmissionError("recipe namespace contains undeclared or missing members")
        entries = tuple(key for key in binding.node_keys if not members.intersection(nodes[key].requires))
        used = {parent for key in members for parent in nodes[key].requires if parent in members}
        exits = tuple(key for key in binding.node_keys if key not in used)
        if entries != binding.entry_keys or exits != binding.exit_keys:
            raise WorkflowAdmissionError("recipe entry/exit binding differs from its topology")
        for key in members:
            if nodes[key].config.get("execution_mode") == "team" or "mas_team" in nodes[key].config:
                raise WorkflowAdmissionError("recipe members must be direct or subagent leaves")
            owners[key] = binding
    for node in blueprint.nodes:
        own = owners.get(node.key)
        for parent in node.requires:
            upstream = owners.get(parent)
            if own == upstream:
                continue
            if own is not None and node.key not in own.entry_keys:
                raise WorkflowAdmissionError("external recipe inputs must target an entry")
            if upstream is not None and parent not in upstream.exit_keys:
                raise WorkflowAdmissionError("external recipe outputs must originate at an exit")


def admit_recipe_revision(
    session: RuntimeSession, decision: OrchestratorDecision,
) -> WorkflowRevisionSummary | None:
    """Check old Control bindings before any decision-side mutation occurs."""

    old = {binding.instance_id: binding for binding in session.recipe_instances}
    revision = decision.revision
    proposed = revision.blueprint if revision is not None else session.workflow_blueprint
    bindings = revision.recipe_instances if revision is not None else session.recipe_instances
    new = {binding.instance_id: binding for binding in bindings}
    cancelled = set(decision.cancel_recipe_instances)
    if (len(cancelled) != len(decision.cancel_recipe_instances) or cancelled - old.keys()
            or (cancelled and revision is None)):
        raise DecisionRefusedError("recipe cancellation must explicitly name existing whole instances")
    try:
        validate_recipe_bindings(proposed, bindings)
    except WorkflowAdmissionError as exc:
        raise DecisionRefusedError(str(exc)) from exc
    if set(old) - set(new) != cancelled or cancelled.intersection(new):
        raise DecisionRefusedError("removing a recipe binding requires explicit whole-instance cancellation")
    proposed_keys = {node.key for node in proposed.nodes}
    historical_ids = set(old) | {instance_id for fact in session.decisions
                                for instance_id in fact.cancel_recipe_instances}
    for instance_id in historical_ids:
        allowed = set(new[instance_id].node_keys) if instance_id in new else set()
        if any(key.startswith(f"{instance_id}/") and key not in allowed for key in proposed_keys):
            raise DecisionRefusedError("admitted recipe namespace cannot contain replacement tasks")
    for instance_id in cancelled:
        for key in old[instance_id].node_keys:
            if key in proposed_keys:
                raise DecisionRefusedError("recipe cancellation must remove all members")
            node = session.nodes[key]
            replaces_current_stop = (
                node.status is NodeStatus.PENDING_GATE
                and decision.resolution is NodeResolution.REPLACE
                and any(gate.id == decision.gate_id for gate in node.gates)
            )
            if (node.status in {NodeStatus.RUNNING, NodeStatus.PENDING_GATE, NodeStatus.FAILED}
                    and not replaces_current_stop):
                raise DecisionRefusedError("an active or failed recipe member cannot be cancelled")
    for instance_id in set(new) - set(old):
        namespace = f"{instance_id}/"
        if any(key.startswith(namespace) for key in session.nodes):
            raise DecisionRefusedError("recipe instance namespace has already been admitted")
    analysis = (analyze_workflow_revision(session.workflow_blueprint, proposed)
                if revision is not None else None)
    unstarted: set[str] = set()
    for instance_id in set(old) & set(new):
        before, after = old[instance_id], new[instance_id]
        if before != after:
            raise DecisionRefusedError("an admitted recipe binding is immutable")
        for key in before.node_keys:
            original = session.workflow_blueprint.node_spec(key)
            candidate = proposed.node_spec(key)
            if original.model_copy(update={"requires": candidate.requires}) != candidate:
                raise DecisionRefusedError("an admitted recipe member cannot be rewritten")
            if key not in before.entry_keys:
                if candidate.requires != original.requires:
                    raise DecisionRefusedError("recipe internal edges cannot be rewritten")
            elif tuple(parent for parent in candidate.requires if parent in original.requires) != original.requires:
                raise DecisionRefusedError("admitted recipe input edges cannot be removed or reordered")
        never_started = all(session.nodes[key].status is NodeStatus.QUEUED
                            and not session.nodes[key].attempts and not session.nodes[key].gates
                            for key in before.node_keys)
        affected = set(analysis.requeued_node_keys) & set(before.node_keys) if analysis else set()
        if affected and not never_started:
            raise DecisionRefusedError("revision would requeue an already-started recipe instance")
        if never_started:
            unstarted.update(affected)
    if decision.resolution in {NodeResolution.REDO, NodeResolution.REPLACE} and decision.gate_id:
        for binding in session.recipe_instances:
            if binding.instance_id in cancelled:
                continue
            if any(gate.id == decision.gate_id
                   for key in binding.node_keys for gate in session.nodes[key].gates):
                raise DecisionRefusedError("main cannot restart a member inside a declared recipe")
    return replace(analysis, requeued_node_keys=tuple(key for key in analysis.requeued_node_keys
                                                     if key not in unstarted)) if analysis else None
