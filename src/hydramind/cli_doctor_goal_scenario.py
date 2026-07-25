"""Goal-scenario diagnostics for ``hydramind.cli_doctor``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hydramind.cli_support import split_values
from hydramind.runtime import load_env_file


async def run_doctor_goal_scenario(args: Any) -> int:
    trace_path = (
        Path(args.trace_path)
        if args.trace_path
        else Path(args.artifact_root) / "goal-scenario-trace.jsonl"
    )
    try:
        load_env_file(args.env_file)
        tool_names = tuple(split_values(args.tool))
        required_tools = tuple(split_values(args.required_tool)) or tool_names
        if not tool_names:
            payload = {
                "ok": False,
                "reason": "no_tools",
                "trace_path": str(trace_path),
            }
            print(json.dumps(payload, ensure_ascii=False, default=str))
            return 1
        missing_required = sorted(set(required_tools) - set(tool_names))
        if missing_required:
            payload = {
                "ok": False,
                "reason": "required_tool_not_available",
                "missing_required_tools": missing_required,
                "tools": tool_names,
                "trace_path": str(trace_path),
            }
            print(json.dumps(payload, ensure_ascii=False, default=str))
            return 1
        payload = {
            "ok": False,
            "reason": "required_tools_unsupported",
            "message": (
                "goal-scenario requires a typed required-effect verification "
                "contract before it can run"
            ),
            "tools": tool_names,
            "required_tools": required_tools,
            "trace_path": str(trace_path),
        }
        print(json.dumps(payload, ensure_ascii=False, default=str))
        return 1
    except Exception as exc:
        payload = {
            "ok": False,
            "reason": "exception",
            "provider": str(args.provider),
            "planner": str(args.planner),
            "trace_path": str(trace_path),
            "error_type": type(exc).__name__,
            "error": str(exc),
        }
        print(json.dumps(payload, ensure_ascii=False, default=str))
        return 1
__all__ = ["run_doctor_goal_scenario"]
