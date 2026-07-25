"""Shared helpers for HydraMind CLI command modules."""

from __future__ import annotations

import os


def split_values(items: list[str]) -> list[str]:
    out: list[str] = []
    for item in items:
        out.extend(part.strip() for part in item.split(",") if part.strip())
    return out


def env_present(key: str) -> bool:
    value = os.environ.get(key)
    return isinstance(value, str) and bool(value.strip())
